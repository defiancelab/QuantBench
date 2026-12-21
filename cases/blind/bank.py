"""Thin loader for runtime-safe blind question files and raw row-level table inventory.

Questions live directly as clean JSON files by market category under `cases/blind/questions/`.
Simulated scenario CSVs live separately under `cases/blind/raw_tables/`.
Zero answer keys, zero rubrics, and zero sealed windows exist under `cases/blind/`.
"""

from __future__ import annotations

from defiance_quant_bench.common import strict as parse_json, fingerprint, require
from pathlib import Path
from typing import Any

from defiance_quant_bench.contracts import (
    BlindCase,
    BlindParsingBatch,
    BlindParsingCase,
    BlindTurn,
)

BLIND_DIR = Path(__file__).resolve().parent
QUESTIONS_DIR = BLIND_DIR / "questions"
RAW_TABLES_DIR = BLIND_DIR / "raw_tables"

CATEGORY_ORDER: tuple[str, ...] = (
    "prediction_markets",
    "crypto_perps",
    "spot_crypto",
    "stock_perps",
    "cash_equities",
    "forex",
    "commodities",
    "multi_asset",
    "liquidity_pools",
)


def load_blind_cases() -> tuple[
    tuple[BlindCase, ...], dict[str, tuple[BlindCase, ...]]
]:
    all_cases: list[BlindCase] = []
    by_category: dict[str, tuple[BlindCase, ...]] = {}
    for category in CATEGORY_ORDER:
        path = QUESTIONS_DIR / f"{category}.json"
        raw_items = parse_json(path.read_text(encoding="utf-8"))
        cat_cases: list[BlindCase] = []
        for item in raw_items:
            turns = tuple(
                BlindTurn(turn=int(t["turn"]), prompt=str(t["prompt"]))
                for t in item["turns"]
            )
            kwargs: dict[str, Any] = {
                "case_id": str(item["case_id"]),
                "title": str(item["title"]),
                "as_of": str(item["as_of"]),
                "snapshot_dir": str(item["snapshot_dir"]),
                "starting_state": dict(item["starting_state"]),
                "turns": turns,
                "raw_tables": tuple(str(x) for x in (item.get("raw_tables") or ())),
                "history_window_messages": item.get("history_window_messages"),
            }
            if "allowed_tools" in item:
                kwargs["allowed_tools"] = tuple(str(x) for x in item["allowed_tools"])
            if "initial_memory_notes" in item:
                kwargs["initial_memory_notes"] = tuple(
                    dict(n) for n in item["initial_memory_notes"]
                )
            case = BlindCase(**kwargs)
            cat_cases.append(case)
            all_cases.append(case)
        by_category[category] = tuple(cat_cases)
    return tuple(all_cases), by_category


def load_blind_parsing_batches() -> tuple[
    tuple[BlindParsingBatch, ...], tuple[BlindParsingCase, ...]
]:
    raw = parse_json((QUESTIONS_DIR / "parsing.json").read_text(encoding="utf-8"))
    batches: list[BlindParsingBatch] = []
    flat: list[BlindParsingCase] = []
    if raw and isinstance(raw[0], dict) and "items" in raw[0]:
        for b in raw:
            items = tuple(
                BlindParsingCase(
                    case_id=str(it["case_id"]),
                    initial_state=dict(it["initial_state"]),
                    prompt=str(it["prompt"]),
                )
                for it in b["items"]
            )
            batches.append(
                BlindParsingBatch(
                    batch_id=str(b["batch_id"]), title=str(b["title"]), items=items
                )
            )
            flat.extend(items)
    else:
        for idx in range(0, len(raw), 10):
            chunk = raw[idx : idx + 10]
            items = tuple(
                BlindParsingCase(
                    case_id=str(it["case_id"]),
                    initial_state=dict(it["initial_state"]),
                    prompt=str(it["prompt"]),
                )
                for it in chunk
            )
            batches.append(
                BlindParsingBatch(
                    batch_id=f"PB-{idx // 10 + 1:02d}",
                    title=f"Batch {idx // 10 + 1}",
                    items=items,
                )
            )
            flat.extend(items)
    # Topic-grouped source bands reveal the intended action by adjacency.
    # Each fixed evaluation batch draws one item from every source band with no hint title.
    n_bands = len(batches)
    per_band = len(batches[0].items) if batches else 0
    require(
        n_bands == 10 and per_band >= 1 and all(len(b.items) == per_band for b in batches),
        "Expected ten balanced parsing source bands",
    )
    require(len({i.case_id for i in flat}) == n_bands * per_band, "Repeated parsing item")
    bands = [
        sorted(b.items, key=lambda i: fingerprint(["ed1-band", i.case_id]))
        for b in batches
    ]
    panels = []
    for n in range(per_band):
        column = [row[n] for row in bands]
        items = tuple(sorted(column, key=lambda i: fingerprint(["ed1-mix", i.case_id])))
        panels.append(
            BlindParsingBatch(
                batch_id=f"PB-{n + 1:02d}", title=f"Batch {n + 1}", items=items
            )
        )
    return tuple(panels), tuple(flat)


BLIND_CASES, BLIND_CASES_BY_CATEGORY = load_blind_cases()
BLIND_PARSING_BATCHES, BLIND_PARSING_CASES = load_blind_parsing_batches()
BLIND_EVIDENCE: dict[str, dict[str, Any]] = {}
